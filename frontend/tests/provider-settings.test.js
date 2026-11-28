import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  createMockProviderConfig, isProviderConfigured, mockProviderRoute, providerRequest, supportsVision, uniqueModelNames,
} from '../src/provider-settings.js';
import { createRefineSession, finishRefineTurn } from '../src/refine-chat.js';

test('offline presets include the nine providers and permit local Ollama without a key', () => {
  const { providers } = createMockProviderConfig();
  assert.deepEqual(providers.map(({ id }) => id), [
    'deepseek', 'dashscope', 'zhipu', 'siliconflow', 'openai', 'gemini', 'openrouter', 'ollama', 'custom',
  ]);
  assert.equal(isProviderConfigured(providers.find(({ id }) => id === 'ollama')), true);
  assert.equal(isProviderConfigured(providers.find(({ id }) => id === 'custom')), false);
  const deepseek = providers.find(({ id }) => id === 'deepseek');
  assert.deepEqual(deepseek.models, ['deepseek-flash', 'deepseek-v4-pro']);
  assert.equal(supportsVision(deepseek, 'deepseek-flash'), true);
  assert.equal(supportsVision(deepseek, 'deepseek-v4-pro'), false);
  assert.ok(providers.find(({ id }) => id === 'openrouter').models.includes('deepseek/deepseek-chat'));
  const qwen = providers.find(({ id }) => id === 'dashscope');
  assert.equal(supportsVision(qwen, 'qwen-vl-plus'), true);
  assert.equal(supportsVision(qwen, 'qwen-plus'), false);
  assert.equal(supportsVision(qwen, 'qwen-vl-new'), true);
});

test('follow mode uses text first, then vision when its key is cleared', () => {
  const config = createMockProviderConfig();
  config.routing.text = { provider_id: 'deepseek', model: 'deepseek-flash' };
  assert.deepEqual(mockProviderRoute(config, 'code'), { provider: 'DeepSeek', model: 'deepseek-flash' });
  config.providers.find(({ id }) => id === 'deepseek').api_key = '';
  assert.deepEqual(mockProviderRoute(config, 'code'), { provider: 'OpenAI', model: 'gpt-4o' });
  config.routing.code = { provider_id: 'ollama', model: 'qwen2.5:14b' };
  assert.deepEqual(mockProviderRoute(config, 'code'), { provider: 'Ollama', model: 'qwen2.5:14b' });
});

test('provider actions send the exact provider ID and the untouched saved key mask', () => {
  const provider = createMockProviderConfig().providers.find(({ id }) => id === 'deepseek');
  assert.deepEqual(providerRequest(provider, ' deepseek-v4-pro '), {
    provider_id: 'deepseek', base_url: 'https://api.deepseek.com', api_key: '••••••••',
    model: 'deepseek-v4-pro', requires_api_key: true,
  });
  assert.deepEqual(uniqueModelNames([' model-a ', '', 'model-a', 'model-b']), ['model-a', 'model-b']);
});

test('refinement stores the provider from the server response even when clarification has no candidate', () => {
  const target = { kind: 'block', label: '结论' };
  const session = createRefineSession('session', target, '', { start: 0, end: 0, scope: 'block' });
  const result = finishRefineTurn(session, {
    assistant_reply: '请确认读数', revised_text: '', provider_used: 'DeepSeek', model_used: 'deepseek-v4-pro',
  });
  assert.deepEqual(result.lastRoute, { provider: 'DeepSeek', model: 'deepseek-v4-pro' });
  assert.equal(result.versions.length, 1);
});
