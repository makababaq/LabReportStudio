const STORAGE_GROUPS = [
  { key: 'core', label: '核心配置与输出' },
  { key: 'assets', label: '模版与写作规则库' },
  { key: 'cache', label: '草稿、缓存与运行日志' },
];

const CLEARABLE_KEYS = new Set(['guides_cache', 'drafts_temp', 'logs_old']);
const SAMPLE_OUTPUTS = { size_bytes: 19_503_514, file_count: 24 };

export function groupStorageItems(items) {
  return STORAGE_GROUPS.map((group) => ({ ...group, items: items.filter((item) => item.group === group.key) }));
}

export function formatStorageBytes(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = Number.isFinite(bytes) ? Math.max(0, bytes) : 0;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${Number(value.toFixed(unit === 0 ? 0 : 1))} ${units[unit]}`;
}

export function createMockStorage() {
  const project = 'C:\\LabReportStudio';
  const rows = [
    ['config_file', 'core', '应用配置', '保存模型和默认封面设置。', 'backend\\config.json', 1540, 1, { is_file: true }],
    ['outputs', 'core', '成稿导出', '存放导出的 Word、PDF 和 LaTeX 文件。', 'data\\outputs', SAMPLE_OUTPUTS.size_bytes, SAMPLE_OUTPUTS.file_count],
    ['builtin_assets', 'assets', '内置资产', '随应用提供的模版和写作规则。', 'backend\\builtin', 610_055, 9, { readonly: true }],
    ['custom_templates', 'assets', '自定义模版', '保存导入的模版与槽位规则。', 'data\\templates\\custom', 4_700_000, 7],
    ['custom_skills', 'assets', '自定义写作规则', '保存手动添加的写作规则。', 'data\\skills\\custom', 7780, 3],
    ['presets', 'assets', '课程预设', '保存常用课程和封面组合。', 'data\\presets', 5100, 4],
    ['drafts', 'cache', '草稿与素材', '保存报告草稿、实验图片和源文件。', 'data\\drafts', 9_930_005, 21],
    ['contexts', 'cache', '参考文档', '保存导入的参考资料。', 'data\\contexts', 220_000, 3],
    ['guides_cache', 'cache', '指导书缓存', '保存指导书分页和预览。', 'data\\guides', 3_820_000, 12],
    ['drafts_temp', 'cache', '草稿临时文件', '保存草稿处理过程中的临时文件。', 'data\\drafts\\temp', 140_000, 5],
    ['logs', 'cache', '运行日志', '保存当前与轮转日志。', 'data\\logs', 800_000, 3],
    ['logs_old', 'cache', '旧日志', '仅清理已轮转的日志。', 'data\\logs', 690_000, 2],
  ];
  return {
    default_output_dir: `${project}\\data\\outputs`,
    items: rows.map(([key, group, label, description, relative, size_bytes, file_count, options]) => ({
      key, group, label, description, size_bytes, file_count, abs_path: `${project}\\${relative}`,
      exists: true, is_file: false, readonly: false, can_clear: CLEARABLE_KEYS.has(key), ...options,
    })),
    external_tools: [
      { key: 'xelatex', label: 'XeLaTeX', path: 'C:\\texlive\\bin\\windows\\xelatex.exe', ok: true, detail: 'TeX Live（演示）' },
      { key: 'soffice', label: 'LibreOffice', path: 'C:\\Program Files\\LibreOffice\\program\\soffice.exe', ok: true, detail: 'LibreOffice（演示）' },
      { key: 'pandoc', label: 'Pandoc', path: 'C:\\Program Files\\Pandoc\\pandoc.exe', ok: true, detail: 'Pandoc（演示）' },
      { key: 'doc_native_com', label: 'Word / WPS COM', path: null, ok: true, detail: 'Microsoft Word（演示）' },
    ],
  };
}

export function setMockOutputDir(snapshot, path) {
  const output = path || snapshot.default_output_dir;
  return { ...snapshot, items: snapshot.items.map((item) => {
    if (item.key !== 'outputs' || item.abs_path === output) return item;
    return { ...item, abs_path: output, ...(path ? { size_bytes: 0, file_count: 0 } : SAMPLE_OUTPUTS) };
  }) };
}

export function clearMockStorage(snapshot, targets) {
  let freedBytes = 0;
  const oldLogs = targets.includes('logs_old') ? snapshot.items.find((item) => item.key === 'logs_old') : null;
  const items = snapshot.items.map((item) => {
    if (item.key === 'logs' && oldLogs) return {
      ...item, size_bytes: item.size_bytes - oldLogs.size_bytes, file_count: item.file_count - oldLogs.file_count,
    };
    if (!item.can_clear || !CLEARABLE_KEYS.has(item.key) || !targets.includes(item.key)) return item;
    freedBytes += item.size_bytes;
    return { ...item, size_bytes: 0, file_count: 0 };
  });
  return { ...snapshot, items, freed_bytes: freedBytes };
}

export async function writeClipboardText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (error) {
      if (!document.execCommand) throw error;
    }
  }
  const focused = document.activeElement;
  const field = document.createElement('textarea');
  field.value = text;
  field.readOnly = true;
  field.style.position = 'fixed';
  field.style.opacity = '0';
  document.body.append(field);
  try {
    field.select();
    if (!document.execCommand('copy')) throw new Error('clipboard unavailable');
  } finally {
    field.remove();
    focused?.focus?.({ preventScroll: true });
  }
}
