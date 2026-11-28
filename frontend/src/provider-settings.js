const presets = [
  ['deepseek', 'DeepSeek', 'https://api.deepseek.com',
    ['deepseek-flash', 'deepseek-v4-pro'], ['deepseek-flash']],
  ['dashscope', '阿里云百炼 / 通义千问', 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    ['qwen-vl-max', 'qwen-vl-plus', 'qwen-plus'], ['qwen-vl-*']],
  ['zhipu', '智谱 BigModel', 'https://open.bigmodel.cn/api/paas/v4',
    ['glm-4v-plus', 'glm-4-plus', 'glm-4-flash'], ['glm-4v-plus']],
  ['siliconflow', '硅基流动', 'https://api.siliconflow.cn/v1',
    ['Qwen/Qwen2.5-VL-72B-Instruct', 'deepseek-ai/DeepSeek-V3', 'deepseek-ai/DeepSeek-R1'], ['Qwen/Qwen2.5-VL-72B-Instruct']],
  ['openai', 'OpenAI', 'https://api.openai.com/v1', ['gpt-4o', 'gpt-4o-mini'], ['gpt-4o', 'gpt-4o-mini']],
  ['gemini', 'Google Gemini', 'https://generativelanguage.googleapis.com/v1beta/openai',
    ['gemini-2.5-flash', 'gemini-2.5-pro'], ['gemini-2.5-flash', 'gemini-2.5-pro']],
  ['openrouter', 'OpenRouter', 'https://openrouter.ai/api/v1',
    ['openai/gpt-4o', 'deepseek/deepseek-chat'], ['openai/gpt-4o']],
  ['ollama', 'Ollama', 'http://127.0.0.1:11434/v1',
    ['qwen2.5vl:7b', 'qwen2.5:14b'], ['qwen2.5vl:7b'], false],
  ['custom', '自定义兼容接口', '', [], []],
];

export const PROVIDER_KEY_MASK = '••••••••';
export const EMPTY_TARGET = { provider_id: '', model: '' };

export function createProviderConfig(mock = false) {
  const providers = presets.map(([id, name, base_url, models, supports_vision_models, requires_api_key = true]) => ({
    id, name, base_url, preset: true, enabled: true, requires_api_key,
    api_key: mock && ['deepseek', 'openai'].includes(id) ? PROVIDER_KEY_MASK : '',
    models: models.slice(),
    supports_vision_models: supports_vision_models.slice(),
  }));
  return {
    providers,
    routing: {
      vision: { provider_id: 'openai', model: 'gpt-4o' },
      text: { provider_id: 'openai', model: 'gpt-4o-mini' },
      code: null,
    },
  };
}

export function createMockProviderConfig() {
  return createProviderConfig(true);
}

export function uniqueModelNames(models) {
  return [...new Set(models.filter((model) => typeof model === 'string').map((model) => model.trim()).filter(Boolean))];
}

export function isProviderConfigured(provider) {
  return Boolean(provider?.enabled && provider.base_url.trim() && (!provider.requires_api_key || provider.api_key.trim()));
}

export function supportsVision(provider, model) {
  const name = model.trim().toLowerCase();
  return Boolean(name && provider?.supports_vision_models.some((entry) => {
    const pattern = entry.toLowerCase();
    return pattern.endsWith('*') ? name.startsWith(pattern.slice(0, -1)) : name === pattern;
  }));
}

export function providerRequest(provider, model) {
  return {
    provider_id: provider.id,
    base_url: provider.base_url.trim(),
    api_key: provider.api_key,
    model: model.trim(),
    requires_api_key: provider.requires_api_key,
  };
}

export function mockProviderRoute({ providers, routing }, role) {
  const routes = role === 'vision' ? [routing.vision]
    : role === 'code' && routing.code ? [routing.code]
      : [routing.text, routing.vision];
  for (const route of routes) {
    const provider = providers.find(({ id }) => id === route?.provider_id);
    if (route?.model.trim() && isProviderConfigured(provider)) return { provider: provider.name, model: route.model.trim() };
  }
  return null;
}

export function legacyRefineProvider(settings, model) {
  if (!model || !settings.base_url) return '';
  const cleanUrl = (url) => url.trim().replace(/\/+$/, '');
  const provider = settings.providers.find((entry) => cleanUrl(entry.base_url) === cleanUrl(settings.base_url));
  return provider?.name || '兼容接口';
}
