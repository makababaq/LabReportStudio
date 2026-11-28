import React, { useId, useState } from 'react';
import { Eye, EyeOff, Plus, Server, Workflow } from 'lucide-react';
import {
  EMPTY_TARGET, isProviderConfigured, mockProviderRoute, PROVIDER_KEY_MASK, providerRequest, supportsVision, uniqueModelNames,
} from './provider-settings.js';

const input = 'w-full min-w-0 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-900 disabled:bg-slate-50';
const button = 'inline-flex shrink-0 items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:border-blue-300 hover:text-blue-800 disabled:opacity-50';
const label = 'mb-1 block text-xs font-medium text-slate-600';
const roles = [
  ['vision', '识图与初稿生成'],
  ['text', '对话润色与小结'],
  ['code', '写代码与代码精修'],
];

function TargetRow({ role, title, settings, onChoose }) {
  const listId = useId();
  const providerId = useId();
  const modelId = useId();
  const follow = role === 'code' && !settings.routing.code;
  const target = settings.routing[role] || EMPTY_TARGET;
  const provider = settings.providers.find(({ id }) => id === target.provider_id);
  const follows = follow ? mockProviderRoute(settings, 'code') : null;

  return (
    <div className="grid min-w-0 gap-2 rounded-lg border border-slate-200 p-3 sm:grid-cols-[minmax(9rem,0.8fr)_minmax(0,1fr)_minmax(0,1.15fr)]">
      <div className="space-y-1">
        <h3 className="text-xs font-semibold text-slate-900">{title}</h3>
        {role === 'vision' && <p className="text-[11px] text-slate-500">图片和指导书任务需选择多模态模型</p>}
        {role === 'text' && <p className="text-[11px] text-slate-500">可选择 DeepSeek 等文本模型</p>}
        {role === 'code' && (
          <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
            <input type="checkbox" checked={follow} onChange={(event) => onChoose(
              role, event.target.checked ? null : { ...(settings.routing.text?.provider_id ? settings.routing.text : settings.routing.vision || EMPTY_TARGET) },
            )} />
            跟随润色模型
          </label>
        )}
      </div>
      {follow ? (
        <p className="self-center break-words text-xs text-slate-600 sm:col-span-2">
          {follows ? `${follows.provider} / ${follows.model}` : '跟随文本路由，未配置时使用识图路由'}
        </p>
      ) : (
        <>
          <div className="min-w-0">
            <label htmlFor={providerId} className={label}>提供商</label>
            <select id={providerId} aria-label={`${title}提供商`} className={input} value={target.provider_id}
              onChange={(event) => {
                const chosen = settings.providers.find(({ id }) => id === event.target.value);
                onChoose(role, { provider_id: event.target.value, model: chosen?.models[0] || '' });
              }}>
              <option value="">{role === 'text' ? '未设置 · 使用识图路由' : '选择提供商'}</option>
              {settings.providers.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.name}{isProviderConfigured(entry) ? ' · 已配置' : entry.enabled ? '' : ' · 已停用'}
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-0">
            <label htmlFor={modelId} className={label}>模型</label>
            <input id={modelId} aria-label={`${title}模型`} className={`${input} font-mono`} list={listId}
              disabled={!provider} value={target.model} placeholder="选择或输入模型 ID"
              onChange={(event) => onChoose(role, { ...target, model: event.target.value })} />
            <datalist id={listId}>{provider?.models.map((model) => <option key={model} value={model} />)}</datalist>
          </div>
          {role === 'vision' && provider && target.model.trim() && !supportsVision(provider, target.model) && (
            <p className="rounded-md bg-amber-50 px-2.5 py-2 text-[11px] leading-relaxed text-amber-900 sm:col-span-3">
              当前模型未标记为支持图片输入。可选择 DeepSeek Flash、Qwen-VL、GPT-4o 或 Gemini 等多模态模型。
            </p>
          )}
        </>
      )}
    </div>
  );
}

export default function ProviderSettings({ settings, onChange, disabled, onTest, onPullModels }) {
  const [selectedId, setSelectedId] = useState('openai');
  const [revealKey, setRevealKey] = useState(false);
  const [newModel, setNewModel] = useState('');
  const [testModelId, setTestModelId] = useState(null);
  const [pending, setPending] = useState('');
  const [feedback, setFeedback] = useState(null);
  const testModelsId = useId();
  const provider = settings.providers.find(({ id }) => id === selectedId) || settings.providers[0];
  if (!provider) return null;

  const locked = disabled || Boolean(pending);
  const defaultTestModel = Object.values(settings.routing).find((target) => target?.provider_id === provider.id)?.model;
  const testModel = testModelId ?? (defaultTestModel || provider.models[0] || '');
  const custom = !provider.preset || provider.id === 'custom';
  const select = (id) => {
    setSelectedId(id);
    setRevealKey(false);
    setTestModelId(null);
    setNewModel('');
    setFeedback(null);
  };

  const updateProvider = (change) => {
    onChange((current) => ({
      ...current,
      providers: current.providers.map((entry) => entry.id === provider.id ? { ...entry, ...change } : entry),
    }));
    setFeedback(null);
  };

  const addProvider = () => {
    const id = `custom-${crypto.randomUUID()}`;
    const additional = {
      id, name: '自定义提供商', base_url: '', api_key: '', preset: false, enabled: true,
      models: [], supports_vision_models: [], requires_api_key: true,
    };
    onChange((current) => ({ ...current, providers: [...current.providers, additional] }));
    select(id);
  };

  const addModel = () => {
    if (!newModel.trim()) return;
    updateProvider({ models: uniqueModelNames([...provider.models, newModel]) });
    setNewModel('');
  };

  const chooseRoute = (role, target) => onChange((current) => ({
    ...current, routing: { ...current.routing, [role]: target },
  }));

  const runAction = async (action) => {
    setPending(action);
    setFeedback(null);
    const request = providerRequest(provider, testModel);
    try {
      if (action === 'test') {
        const result = await onTest(request);
        setFeedback({
          ok: result.ok,
          message: result.ok ? `连通正常 · ${result.latency_ms}ms` : result.message || '连通性测试失败。',
        });
      } else {
        const result = await onPullModels(request);
        const models = uniqueModelNames(result?.models || []);
        if (models.length) {
          updateProvider({ models: uniqueModelNames([...provider.models, ...models]) });
          setFeedback({ ok: true, message: `已读取 ${models.length} 个模型。` });
        }
      }
    } catch (error) {
      setFeedback(action === 'pull'
        ? { ok: true, message: '当前使用已配置的模型列表。' }
        : { ok: false, message: error.message || '连通性测试失败。' });
    } finally {
      setPending('');
    }
  };

  return (
    <fieldset disabled={locked} className="min-w-0 space-y-4">
      <section className="min-w-0 space-y-4 rounded-xl border border-slate-200 bg-white p-5" aria-label="模型提供商管理">
        <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900">
          <Server className="size-4 text-blue-700" aria-hidden="true" /> 模型提供商
        </h2>
        <div className="flex flex-wrap gap-1.5">
          {settings.providers.map((entry) => (
            <button type="button" key={entry.id} aria-pressed={entry.id === provider.id}
              onClick={() => select(entry.id)}
              className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2.5 py-1.5 text-xs font-medium disabled:opacity-60 ${entry.id === provider.id
                ? 'border-blue-300 bg-blue-50 text-blue-900' : 'border-slate-200 text-slate-700 hover:bg-slate-50'}`}>
              <span className="truncate">{entry.name}</span>
              {isProviderConfigured(entry) && (
                <span className="flex shrink-0 items-center gap-1 text-[10px] text-emerald-700">
                  <span className="size-1.5 rounded-full bg-emerald-500" aria-hidden="true" />已配置
                </span>
              )}
            </button>
          ))}
          <button type="button" onClick={addProvider} className={`${button} rounded-full`}>
            <Plus className="size-3" aria-hidden="true" /> 新增自定义
          </button>
        </div>

        <div className="grid min-w-0 gap-3 border-t border-slate-100 pt-4 sm:grid-cols-2">
          {custom && (
            <label className="min-w-0">
              <span className={label}>提供商名称</span>
              <input className={input} value={provider.name} onChange={(event) => updateProvider({ name: event.target.value })} />
            </label>
          )}
          <label className="flex min-w-0 items-center gap-1.5 text-xs font-medium text-slate-600 sm:justify-self-end"
            style={custom ? undefined : { order: -1, gridColumn: '1 / -1' }}>
            <input type="checkbox" checked={provider.enabled} onChange={(event) => updateProvider({ enabled: event.target.checked })} />
            启用此提供商
          </label>
          <label className="min-w-0">
            <span className={label}>Base URL</span>
            <input className={`${input} font-mono`} spellCheck={false}
              value={provider.base_url} placeholder="https://example.com/v1"
              onChange={(event) => updateProvider({ base_url: event.target.value })} />
          </label>
          <div className="min-w-0">
            <label htmlFor="pool-api-key" className={label}>API Key</label>
            <div className="flex gap-2">
              <input id="pool-api-key" className={`${input} font-mono`} autoComplete="new-password" spellCheck={false}
                type={revealKey ? 'text' : 'password'} value={provider.api_key}
                placeholder={provider.requires_api_key ? '填写此提供商的密钥' : '此接口免填'}
                onFocus={provider.api_key === PROVIDER_KEY_MASK ? (event) => event.target.select() : undefined}
                onChange={(event) => updateProvider({ api_key: event.target.value })} />
              <button type="button" onClick={() => setRevealKey(!revealKey)} className={button}
                title={revealKey ? '隐藏密钥' : '显示密钥'} aria-label={revealKey ? '隐藏密钥' : '显示密钥'}>
                {revealKey ? <EyeOff className="size-4" aria-hidden="true" /> : <Eye className="size-4" aria-hidden="true" />}
              </button>
            </div>
            {provider.api_key === PROVIDER_KEY_MASK && <p className="mt-1 text-[11px] text-slate-500">密钥已保存。输入新值可替换，清空后保存可移除。</p>}
            {!provider.requires_api_key && <p className="mt-1 text-[11px] text-slate-500">此接口可免填密钥。</p>}
          </div>
          {custom && (
            <label className="flex items-center gap-1.5 text-xs text-slate-600 sm:col-span-2">
              <input type="checkbox" checked={provider.requires_api_key}
                onChange={(event) => updateProvider({ requires_api_key: event.target.checked })} />
              此接口需要 API Key
            </label>
          )}
          <div className="min-w-0 space-y-2 sm:col-span-2">
            <h3 className="text-xs font-medium text-slate-600">可用模型</h3>
            <div className="flex flex-wrap gap-1.5">
              {provider.models.map((model) => {
                const vision = supportsVision(provider, model);
                const explicit = provider.supports_vision_models.includes(model);
                return (
                  <div key={model} className="flex max-w-full items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px]">
                    <span className="min-w-0 break-all font-mono text-slate-800">{model}</span>
                    <button type="button" aria-label={`${model} 支持图片`} aria-pressed={vision} disabled={vision && !explicit}
                      title={vision ? '支持图片输入' : '标记此模型支持图片输入'}
                      onClick={() => updateProvider({
                        supports_vision_models: explicit ? provider.supports_vision_models.filter((item) => item !== model) : [...provider.supports_vision_models, model],
                      })}
                      className={`shrink-0 rounded px-1 py-0.5 ${vision ? 'bg-blue-50 text-blue-800' : 'bg-slate-100 text-slate-600'}`}>
                      {vision ? '多模态' : '标为多模态'}
                    </button>
                  </div>
                );
              })}
            </div>
            <div className="flex flex-wrap gap-1.5">
              <input aria-label="新增模型 ID" className={`${input} min-w-40 flex-1 font-mono`}
                placeholder="输入模型 ID" value={newModel} onChange={(event) => setNewModel(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    addModel();
                  }
                }} />
              <button type="button" className={button} disabled={!newModel.trim()} onClick={addModel}>添加模型</button>
              <button type="button" className={button} disabled={!provider.base_url.trim()} onClick={() => runAction('pull')}>
                {pending === 'pull' ? '正在拉取…' : '拉取模型列表'}
              </button>
            </div>
          </div>
          <div className="min-w-0 space-y-2 sm:col-span-2">
            <div className="flex flex-wrap items-end gap-2">
              <label className="min-w-40 flex-1">
                <span className={label}>连通性测试模型</span>
                <input className={`${input} font-mono`} list={testModelsId} value={testModel}
                  placeholder="选择或输入模型 ID" onChange={(event) => {
                    setTestModelId(event.target.value);
                    setFeedback(null);
                  }} />
                <datalist id={testModelsId}>{provider.models.map((model) => <option key={model} value={model} />)}</datalist>
              </label>
              <button type="button" className={button} disabled={!provider.base_url.trim() || !testModel.trim()} onClick={() => runAction('test')}>
                {pending === 'test' ? '正在测试…' : '测试连通性'}
              </button>
            </div>
            {feedback && (
              <p role={feedback.ok ? 'status' : 'alert'} className={`break-words text-xs ${feedback.ok ? 'text-emerald-700' : 'text-red-700'}`}>
                {feedback.message}
              </p>
            )}
          </div>
        </div>
      </section>

      <section className="space-y-3 rounded-xl border border-slate-200 bg-white p-5" aria-label="按任务分配模型">
        <h2 className="flex items-center gap-2 text-sm font-bold text-slate-900">
          <Workflow className="size-4 text-blue-700" aria-hidden="true" /> 按任务分配模型
        </h2>
        {roles.map(([role, title]) => <TargetRow key={role} role={role} title={title} settings={settings} onChoose={chooseRoute} />)}
      </section>
    </fieldset>
  );
}
