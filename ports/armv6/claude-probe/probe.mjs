import { fork } from 'node:child_process';
import { constants, accessSync, mkdtempSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const entry = fileURLToPath(import.meta.url);
const empty = status => ({ status, remaining_pct: null });
const both = status => ({ five_hour: empty(status), seven_day: empty(status) });

function windowResult(window, now) {
  if (window == null) return empty('unavailable');
  if (typeof window !== 'object' || !Object.hasOwn(window, 'utilization')) return empty('invalid');
  const { utilization, resets_at: reset } = window;
  if (utilization === null) return empty('unavailable');
  if (!Number.isFinite(utilization) || utilization < 0 || utilization > 100) return empty('invalid');
  if (reset !== null) {
    if (typeof reset !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(reset)) return empty('invalid');
    const end = Date.parse(reset);
    if (!Number.isFinite(end)) return empty('invalid');
    const day = reset.slice(0, 10);
    if (new Date(day + 'T00:00:00Z').toISOString().slice(0, 10) !== day) return empty('invalid');
    if (end <= now) return empty('stale');
  }
  return { status: reset === null ? 'unknown_reset' : 'ok', remaining_pct: 100 - utilization };
}

export function summarize(report, now = Date.now()) {
  if (typeof report?.rate_limits_available !== 'boolean') return both('invalid');
  const limits = report.rate_limits;
  if (limits === null) return both('unavailable');
  if (!report.rate_limits_available || !limits || typeof limits !== 'object' || Array.isArray(limits)) return both('invalid');
  return { five_hour: windowResult(limits.five_hour, now), seven_day: windowResult(limits.seven_day, now) };
}

async function requestUsage(executable) {
  const { query } = await import('@anthropic-ai/claude-agent-sdk');
  let finish;
  const finished = new Promise(resolve => { finish = resolve; });
  async function* noMessages() { await finished; }
  const session = query({ prompt: noMessages(), options: {
    pathToClaudeCodeExecutable: executable, cwd: process.cwd(), persistSession: false,
    settingSources: [], strictMcpConfig: true, mcpServers: {}, tools: [], plugins: [],
  } });
  try {
    await session.initializationResult();
    const report = await session.usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET({ skipBehaviors: true });
    return summarize(report);
  } finally {
    finish();
    session.close();
  }
}

export async function probe(executable, profile, seconds = 240) {
  if (!isAbsolute(executable) || !isAbsolute(profile) || !Number.isInteger(seconds) || seconds < 1 || seconds > 900)
    throw new Error('invalid arguments');
  accessSync(executable, constants.X_OK);
  const dir = statSync(profile);
  if (!dir.isDirectory() || dir.uid !== process.getuid() || (dir.mode & 0o077)) throw new Error('private directory required');
  const cwd = mkdtempSync(join(tmpdir(), 'quota-claude-probe-'));
  let worker, timer, interrupt;
  try {
    worker = fork(entry, [executable], { cwd, detached: true, execArgv: [], stdio: ['ignore', 'ignore', 'ignore', 'ipc'],
      env: { HOME: profile, CLAUDE_CONFIG_DIR: profile, PATH: '/usr/local/bin:/usr/bin:/bin', LANG: 'C.UTF-8' } });
    // The fresh process group includes the official CLI or its emulator. Its raw streams stay private.
    const exited = new Promise(resolve => { worker.once('exit', resolve); worker.once('error', resolve); });
    let replied = false;
    const result = await new Promise(resolve => {
      interrupt = () => resolve(both('interrupted'));
      process.once('SIGTERM', interrupt);
      process.once('SIGINT', interrupt);
      timer = setTimeout(() => resolve(both('timeout')), seconds * 1000);
      worker.once('message', result => { replied = true; resolve(result); });
      worker.once('error', () => resolve(both('query_error')));
      worker.once('exit', () => resolve(both('query_error')));
    });
    if (replied) await Promise.race([exited, delay(2500, undefined, { ref: false })]);
    return result;
  } finally {
    clearTimeout(timer);
    if (interrupt) { process.off('SIGTERM', interrupt); process.off('SIGINT', interrupt); }
    if (worker?.pid) {
      try { process.kill(-worker.pid, 'SIGKILL'); } catch (error) { if (error.code !== 'ESRCH') throw error; }
    }
    rmSync(cwd, { recursive: true, force: true });
  }
}

if (resolve(process.argv[1] || '.') === entry) {
  if (process.send) {
    let result;
    try { result = await requestUsage(process.argv[2]); } catch { result = both('query_error'); }
    process.send(result, () => process.disconnect());
  } else {
    let result;
    try {
      if (process.platform !== 'linux' || ![4, 5].includes(process.argv.length)) throw new Error('invalid arguments');
      result = await probe(process.argv[2], process.argv[3], Number(process.argv[4] ?? 240));
    } catch { result = both('setup_error'); }
    console.log(JSON.stringify(result));
    process.exitCode = Object.values(result).some(window => window.remaining_pct !== null) ? 0 : 1;
  }
}
