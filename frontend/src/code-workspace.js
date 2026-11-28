import { outlineSlotPolicy } from './guide-workspace.js';

const SOURCE_SUFFIXES = {
  c: 'c', h: 'c', cpp: 'cpp', hpp: 'cpp', py: 'python', m: 'matlab', v: 'verilog', sv: 'systemverilog',
  asm: 'assembly', java: 'java', js: 'javascript', ts: 'typescript', sh: 'bash', sql: 'sql', txt: 'text',
};

export const sourceAccept = Object.keys(SOURCE_SUFFIXES).map((suffix) => `.${suffix}`).join(',');
export const codeLanguages = [
  ['text', '纯文本'], ['c', 'C'], ['cpp', 'C++'], ['python', 'Python'], ['matlab', 'MATLAB'],
  ['verilog', 'Verilog'], ['systemverilog', 'SystemVerilog'], ['assembly', '汇编'], ['java', 'Java'],
  ['javascript', 'JavaScript'], ['typescript', 'TypeScript'], ['bash', 'Shell'], ['sql', 'SQL'],
];

export function sourceLanguage(filename) {
  return SOURCE_SUFFIXES[filename.split('.').at(-1)?.toLowerCase()] || 'text';
}

export function sourceLineCount(text) {
  return text ? text.replace(/(?:\r\n|\r|\n)$/, '').split(/\r\n|\r|\n/).length : 0;
}

export function decodeSource(bytes) {
  for (const encoding of ['utf-8', 'gb18030', 'gbk']) {
    try {
      const text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
      if (!text.includes('\0')) return text;
    } catch (error) {
      if (!(error instanceof TypeError || error instanceof RangeError)) throw error;
    }
  }
  throw new Error('无法读取源码文本，请检查文件编码。');
}

export function newCodeAsset({ filename, language, raw_code }) {
  return {
    code_id: `code_local_${crypto.randomUUID().replaceAll('-', '')}`, filename, language, raw_code,
    line_count: sourceLineCount(raw_code), insert_mode: 'verbatim', assigned_target_id: null, note: '',
  };
}

export function codeAssetPayload(assets, slots) {
  return assets.map(({ code_id, filename, language, raw_code, insert_mode, assigned_target_id, note }) => ({
    code_id, filename, language, raw_code, insert_mode,
    assigned_target_id: slots?.some(({ slot_id }) => slot_id === assigned_target_id) ? assigned_target_id : null,
    note,
  }));
}

export function newManualCodeBlock() {
  return {
    code_id: `code_manual_${crypto.randomUUID().replaceAll('-', '')}`, title: '', language: 'text', filename: '',
    code: '', show_line_numbers: false, source_mode: 'manual',
  };
}

export const codeFieldId = (parentFieldId, codeId) => `${parentFieldId}_code_${codeId}`;

const LANGUAGE_PATTERNS = [
  ['python', /\b(?:python\d?|pandas|matplotlib)\b/i], ['matlab', /\b(?:matlab|octave)\b/i],
  ['cpp', /\b(?:c\+\+|cpp)/i], ['c', /(?:\b(?:c51|keil|stm32\w*|arduino|51单片机)\b|单片机|\bC\s*语言)/i],
  ['typescript', /\b(?:typescript|\.ts)\b/i], ['javascript', /\b(?:javascript|node(?:\.js)?)\b/i],
  ['systemverilog', /\bsystemverilog\b/i], ['verilog', /\bverilog\b/i], ['java', /\bjava\b/i],
  ['bash', /\b(?:bash|shell)\b/i], ['assembly', /\b(?:assembly|asm)\b|汇编/i], ['sql', /\bsql\b/i],
];

const languageMentioned = (text) => LANGUAGE_PATTERNS.find(([, pattern]) => pattern.test(text))?.[0];

export function authoredCodeLanguage(preferred = '', context = '', code = '') {
  const platform = preferred.trim();
  if (platform) return languageMentioned(platform) || codeLanguages.find(([id]) => id === platform.toLowerCase())?.[0] || platform;
  if (/^\s*(?:#include\b|(?:int|void|unsigned)\s+\w+\s*\()/m.test(code)) return /\bstd::|#include\s*<iostream>/.test(code) ? 'cpp' : 'c';
  if (/^\s*function\s+(?:\[\w+[^\]]*\]|\w+)\s*=/m.test(code)) return 'matlab';
  if (/^\s*(?:def\s+\w+|(?:from\s+\w+\s+)?import\s+\w+)/m.test(code)) return 'python';
  if (/^\s*(?:const\b|let\b|function\s+\w+\s*\()/m.test(code)) return 'javascript';
  return languageMentioned(context) || (code ? 'text' : 'python');
}

const LEGACY_GENERATED_CODE_TITLE = /^AI\s*(?:编写|生成)\s*(?:的?\s*(?:代码|程序|脚本))?(?:\s*[·|｜-]\s*请实测)?$/iu;

export function getCodeBlockTitle(block) {
  const title = block.title || '';
  return block.source_mode === 'ai_generated' && LEGACY_GENERATED_CODE_TITLE.test(title.trim()) ? '' : title;
}

export function newAuthoredCodeBlock(code, language, codeId = `code_ai_${crypto.randomUUID().replaceAll('-', '')}`) {
  return { code_id: codeId, title: '', language, filename: '', code,
    show_line_numbers: false, source_mode: 'ai_generated' };
}

export function mockAuthoredCode(preferred, context) {
  const language = authoredCodeLanguage(preferred, context);
  if (language === 'c' || language === 'cpp') return {
    language,
    code: `static void set_output(unsigned char state) {\n    /* [待补充: 实际控制引脚与寄存器地址] */\n    (void)state;\n}\n\nint main(void) {\n    /* [待补充: 外设时钟和端口初始化] */\n    set_output(0);\n    return 0;\n}\n`,
  };
  if (language === 'matlab') return {
    language,
    code: `function plot_experiment(path, x_column, y_column)\n    % [待补充: 实验数据 CSV 路径及列名]\n    readings = readtable(path);\n    plot(readings.(x_column), readings.(y_column));\n    grid on;\nend\n`,
  };
  if (/仿真|绘图|\bplot\b/i.test(context)) return {
    language: 'python',
    code: `import argparse\nimport csv\nfrom matplotlib import pyplot as plt\n\ndef main():\n    parser = argparse.ArgumentParser()\n    # [待补充: 实验数据 CSV 路径以及坐标列名]\n    parser.add_argument('csv_path')\n    parser.add_argument('x_column')\n    parser.add_argument('y_column')\n    args = parser.parse_args()\n    with open(args.csv_path, newline='', encoding='utf-8-sig') as source:\n        rows = list(csv.DictReader(source))\n    x = [float(row[args.x_column]) for row in rows]\n    y = [float(row[args.y_column]) for row in rows]\n    plt.plot(x, y)\n    plt.xlabel(args.x_column)\n    plt.ylabel(args.y_column)\n    plt.grid()\n    plt.show()\n\nif __name__ == '__main__':\n    main()\n`,
  };
  return {
    language: 'python',
    code: `import argparse\nimport csv\n\ndef main():\n    parser = argparse.ArgumentParser()\n    # [待补充: 实验数据 CSV 路径及目标列名]\n    parser.add_argument('csv_path')\n    parser.add_argument('column')\n    args = parser.parse_args()\n    with open(args.csv_path, newline='', encoding='utf-8-sig') as source:\n        values = [float(row[args.column]) for row in csv.DictReader(source)]\n    if not values:\n        raise ValueError('所选列没有实测数据')\n    print(f'实测均值: {sum(values) / len(values)}')\n\nif __name__ == '__main__':\n    main()\n`,
  };
}

const CODE_REQUIREMENT = /(?:核心|源|实验|示例|实现|完整)代码|程序清单|源码|(?:编写|撰写|生成|实现|给出)[^。；\n]{0,35}(?:代码|程序|脚本|函数|算法)|(?:编程|程序设计|代码实现)|\b(?:write|implement|generate)\b[^.\n]{0,55}\b(?:code|script|program|function)\b/i;
const CODE_DENIAL = /(?:不要|禁止|无需|不用)[^。；\n]{0,20}(?:代码|程序|脚本)|\b(?:do not|don't|no)\b[^.\n]{0,25}\b(?:code|script|program)\b/i;
export const needsAuthoredCode = (text) => CODE_REQUIREMENT.test(text) && !CODE_DENIAL.test(text);
const SECTION_KEYS = ['objective', 'principle', 'data_analysis', 'conclusion_and_error'];

function codeBlockForAsset(asset) {
  return {
    code_id: asset.code_id, title: '', filename: asset.filename, language: asset.language,
    code: asset.insert_mode === 'excerpt' ? mockCodeRevision(asset.raw_code, asset.language, '仅保留核心函数') : asset.raw_code,
    show_line_numbers: false, source_mode: asset.insert_mode,
  };
}

export function attachMockCodeAssets(draft, request) {
  const assets = request.code_assets || [];
  const allowAI = request.generation_options?.allow_ai_write_code;
  const preferred = request.generation_options?.preferred_code_language;
  const generated = (requirement) => {
    const { code, language } = mockAuthoredCode(preferred, requirement);
    return newAuthoredCodeBlock(code, language);
  };
  if (!assets.length && !allowAI) return draft;
  if (draft.mode === 'guide_planned') {
    const byId = new Map(assets.map((asset) => [asset.code_id, asset]));
    const outline = new Map((request.outline || []).map((section) => [section.section_id, section]));
    return { ...draft, planned_sections: draft.planned_sections.map((section) => {
      const planned = outline.get(section.section_id);
      const requirement = `${section.title || ''}\n${planned?.requirement_summary || ''}`;
      const code_blocks = (planned?.assigned_code_ids || []).flatMap((id) => byId.has(id) ? [codeBlockForAsset(byId.get(id))] : []);
      if (!code_blocks.length && allowAI && needsAuthoredCode(requirement)) code_blocks.push(generated(requirement));
      return { ...section, code_blocks };
    }) };
  }
  if (draft.mode === 'template_slots') {
    if (request.mode === 'guide_planned') {
      const byId = new Map(assets.map((asset) => [asset.code_id, asset]));
      const outline = new Map((request.outline || []).map((section) => [section.section_id, section]));
      return { ...draft, slots: draft.slots.map((slot) => ({ ...slot, sub_items: (slot.sub_items || []).map((item) => {
        if (!outlineSlotPolicy(slot).code) return item;
        const task = outline.get(item.section_id);
        const code_blocks = (task?.assigned_code_ids || []).flatMap((id) => byId.has(id) ? [codeBlockForAsset(byId.get(id))] : []);
        const requirement = `${slot.label}\n${item.title}\n${task?.requirement_summary || ''}`;
        if (!code_blocks.length && allowAI && (slot.slot_role === 'code' || needsAuthoredCode(requirement))) code_blocks.push(generated(requirement));
        return { ...item, code_blocks };
      }) })) };
    }
    const allowed = draft.slots.filter((slot) => slot.allow_code !== false && slot.enabled !== false);
    const needsSource = (slot) => slot.code_only_hint || needsAuthoredCode(`${slot.label || ''}\n${slot.slot_hint || ''}`);
    const locate = (asset) => allowed.find((slot) => slot.slot_id === asset.assigned_target_id) || allowed.find(needsSource) || allowed[0];
    return { ...draft, slots: draft.slots.map((slot) => {
      const assigned = assets.filter((asset) => locate(asset) === slot);
      if (assigned.length) return { ...slot, code_blocks: assigned.map(codeBlockForAsset) };
      return allowAI && allowed.includes(slot) && needsSource(slot)
        ? { ...slot, code_blocks: [generated(`${slot.label || ''}\n${slot.slot_hint || ''}`)] } : slot;
    }) };
  }
  const code_blocks = assets.map(codeBlockForAsset);
  const requirement = `${request.custom_instruction || ''}\n${request.extra_notes || ''}`;
  if (!code_blocks.length && allowAI && needsAuthoredCode(requirement)) code_blocks.push(generated(requirement));
  if (!code_blocks.length) return draft;
  if (draft.steps?.length) return { ...draft, steps: draft.steps.map((step, index) => index ? step : { ...step, code_blocks }) };
  return { ...draft, data_analysis: { ...draft.data_analysis, code_blocks } };
}

export function restoreDraftCodeAssets(draft) {
  const blocks = draft.mode === 'template_slots' ? (draft.slots || []).flatMap((slot) => [slot,
    ...(slot.sub_items || []).map((item) => ({ ...item, slot_id: slot.slot_id })),
  ]) : draft.mode === 'guide_planned' ? draft.planned_sections
    : [...SECTION_KEYS.map((key) => draft[key]), ...(draft.steps || [])];
  const bySection = new Map();
  const assets = (blocks || []).flatMap((block) => (block?.code_blocks || []).filter(({ source_mode }) => source_mode !== 'ai_generated').map(({ filename, language, code }) => {
    const asset = { ...newCodeAsset({ filename: filename || 'snippet.txt', language, raw_code: code }), assigned_target_id: block.slot_id || null };
    if (block.section_id) bySection.set(block.section_id, [...(bySection.get(block.section_id) || []), asset.code_id]);
    return asset;
  }));
  return { assets, bySection };
}

export function normalizedEditorText(source) {
  return source.replace(/\r\n?/g, '\n');
}

function rawOffset(source, normalizedOffset) {
  let offset = 0;
  for (let index = 0; index < normalizedOffset && offset < source.length; index += 1) {
    offset += source[offset] === '\r' && source[offset + 1] === '\n' ? 2 : 1;
  }
  return offset;
}

export function editorRefineRange(source, editorText, range) {
  if (source === editorText) return range;
  if (normalizedEditorText(source) !== editorText) return null;
  return { ...range, start: rawOffset(source, range.start), end: rawOffset(source, range.end) };
}

export function insertCodeTab(source, selectionStart, selectionEnd) {
  const from = rawOffset(source, selectionStart);
  const to = rawOffset(source, selectionEnd);
  return { text: source.slice(0, from) + '    ' + source.slice(to), caret: selectionStart + 4 };
}

export function mockCodeRevision(source, language, instruction) {
  let code = source;
  if (/核心|调试打印/.test(instruction)) {
    code = code.replace(/^[\t ]*(?:printf|console\.(?:log|debug)|print)\s*\([^\r\n]*\);?[\t ]*(?:\r\n|\n|\r|$)/gm, '');
  }
  if (/缩进|空行/.test(instruction)) code = code.replace(/^\t+/gm, (tabs) => '    '.repeat(tabs.length));
  if (/注释/.test(instruction) && code.trim()) {
    const prefix = { python: '#', bash: '#', matlab: '%', assembly: ';', sql: '--', text: '' }[language] ?? '//';
    const eol = code.includes('\r\n') ? '\r\n' : '\n';
    if (prefix && !code.includes(`${prefix} 核心逻辑`)) {
      const afterShebang = code.startsWith('#!') ? code.indexOf('\n') + 1 : 0;
      code = `${code.slice(0, afterShebang)}${prefix} 核心逻辑${eol}${code.slice(afterShebang)}`;
    }
  }
  return code;
}
