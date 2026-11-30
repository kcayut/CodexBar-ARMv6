import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { probe, summarize } from './probe.mjs';

const future = '2099-01-01T00:00:00Z';
const past = '2001-01-01T00:00:00Z';
const win = (utilization, resets_at = future) => ({ utilization, resets_at });
const report = (five_hour, seven_day) => ({ rate_limits_available: true, rate_limits: { five_hour, seven_day },
  session: { total_cost_usd: 99 }, subscription_type: 'private-value' });

test('零、用罄、缺額、缺日期、過期以及錯誤互不影響', () => {
  assert.deepEqual(summarize(report(win(0), win(100))), {
    five_hour: { status: 'ok', remaining_pct: 100 }, seven_day: { status: 'ok', remaining_pct: 0 },
  });
  assert.equal(summarize(report(null, win(12.5, null))).seven_day.remaining_pct, 87.5);
  assert.equal(summarize(report(null, win(12.5, null))).seven_day.status, 'unknown_reset');
  assert.equal(summarize(report(win(1, past), win(-1))).five_hour.status, 'stale');
  for (const wrong of [win(-1), win('0'), win(101), win(30, 'n/a'), win(20, '2099-02-30T00:00:00Z'), []]) {
    assert.equal(summarize(report(wrong, null)).five_hour.status, 'invalid');
  }
  assert.equal(summarize(report(win(null), null)).five_hour.status, 'unavailable');
  assert.equal(summarize({ rate_limits_available: false, rate_limits: null }).five_hour.status, 'unavailable');
  assert.equal(summarize({ session: { total_cost_usd: 6 } }).five_hour.status, 'invalid');
});

test('官方 SDK 只傳 initialize、get_usage，並可終止無回應的子程序', async () => {
  const profile = mkdtempSync(join(tmpdir(), 'quota-probe-test-'));
  const executable = join(profile, 'fake-cli.cjs');
  try {
    writeFileSync(executable, `#!${process.execPath}
const fs = require('node:fs'), dir = process.env.CLAUDE_CONFIG_DIR;
fs.writeFileSync(dir + '/pid', String(process.pid));
console.error('private-fixture-stderr');
require('node:readline').createInterface({ input: process.stdin }).on('line', line => {
  const message = JSON.parse(line);
  fs.appendFileSync(dir + '/wire', JSON.stringify([message.type, message.request?.subtype, message.request?.skip_behaviors]) + '\\n');
  if (fs.existsSync(dir + '/hang')) return;
  const result = message.request?.subtype === 'get_usage' ? ${JSON.stringify(report(win(100), win(0)))} : {};
  process.stdout.write(JSON.stringify({type:'control_response', response:{subtype:'success', request_id:message.request_id, response:result}}) + '\\n');
});
`, { mode: 0o700 });
    const result = await probe(executable, profile, 10);
    assert.deepEqual(result, summarize(report(win(100), win(0))));
    const wire = readFileSync(join(profile, 'wire'), 'utf8').trim().split('\n').map(line => JSON.parse(line));
    assert.deepEqual(wire, [['control_request', 'initialize', null], ['control_request', 'get_usage', true]]);
    writeFileSync(join(profile, 'hang'), '');
    assert.equal((await probe(executable, profile, 2)).five_hour.status, 'timeout');
    const pid = Number(readFileSync(join(profile, 'pid'), 'utf8'));
    for (let attempt = 0; attempt < 30; attempt++) {
      try { process.kill(pid, 0); } catch (error) { assert.equal(error.code, 'ESRCH'); return; }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    assert.fail('假 CLI 未終止');
  } finally { rmSync(profile, { recursive: true, force: true }); }
});
