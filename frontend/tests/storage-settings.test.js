import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  clearMockStorage, createMockStorage, groupStorageItems, formatStorageBytes, setMockOutputDir,
} from '../src/storage-settings.js';

test('storage stats handle both empty and large directories', () => {
  assert.equal(formatStorageBytes(0), '0 B');
  assert.equal(formatStorageBytes(48), '48 B');
  assert.equal(formatStorageBytes(19_503_514), '18.6 MB');
  assert.equal(formatStorageBytes(1_073_741_824), '1 GB');
});

test('mock settings group paths and switch the effective output directory after saving', () => {
  const original = createMockStorage();
  const custom = setMockOutputDir(original, 'E:\\实验报告');
  assert.equal(custom.items.find((item) => item.key === 'outputs').abs_path, 'E:\\实验报告');
  assert.equal(custom.default_output_dir, original.default_output_dir);
  assert.equal(original.items.find((item) => item.key === 'outputs').abs_path, original.default_output_dir);
  assert.deepEqual(setMockOutputDir(custom, '').items.find((item) => item.key === 'outputs'), original.items.find((item) => item.key === 'outputs'));
  assert.deepEqual(groupStorageItems(custom.items).map(({ key }) => key), ['core', 'assets', 'cache']);
});

test('mock cache actions affect only allowlisted cache rows and report released bytes', () => {
  const original = createMockStorage();
  const cache = original.items.find((item) => item.key === 'guides_cache');
  const result = clearMockStorage(original, ['guides_cache', 'guides_cache', 'config_file', 'outputs', '../../Windows']);
  assert.equal(result.freed_bytes, cache.size_bytes);
  assert.equal(result.items.find((item) => item.key === 'guides_cache').file_count, 0);
  assert.equal(result.items.find((item) => item.key === 'config_file'), original.items.find((item) => item.key === 'config_file'));
  assert.equal(result.items.find((item) => item.key === 'outputs'), original.items.find((item) => item.key === 'outputs'));
});

test('clearing mock rotated logs leaves the active log counted', () => {
  const result = clearMockStorage(createMockStorage(), ['logs_old']);
  assert.equal(result.freed_bytes, 690_000);
  const remaining = result.items.find((item) => item.key === 'logs');
  assert.equal(remaining.file_count, 1);
  assert.equal(remaining.size_bytes, 110_000);
});
