import { appendFileSync } from "node:fs";
import { Session } from "node:inspector/promises";
import { SourceMap } from "node:module";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach } from "vitest";

const OUT = process.env.LIBRARIAN_VITEST_RUNS;
const STATE = Symbol.for("librarian.vitest");
const SELF = fileURLToPath(import.meta.url);

async function connect() {
  const session = new Session();
  session.connect();
  const scripts = new Map();
  session.on("Debugger.scriptParsed", ({ params }) => {
    scripts.set(params.scriptId, params);
  });
  await session.post("Debugger.enable");
  await session.post("Profiler.enable");
  await session.post("Profiler.startPreciseCoverage", {
    callCount: true,
    detailed: false,
  });
  return { session, scripts, sources: new Map() };
}

function lines(text) {
  const starts = [0];
  for (let at = text.indexOf("\n"); at !== -1; at = text.indexOf("\n", at + 1)) {
    starts.push(at + 1);
  }
  return starts;
}

function position(starts, offset) {
  let line = 0;
  while (line + 1 < starts.length && starts[line + 1] <= offset) line += 1;
  return { line, column: offset - starts[line] };
}

async function source(state, script, file) {
  const known = state.sources.get(script.scriptId);
  if (known !== undefined) return known;
  const decoded = globalThis.__vitest_worker__?.evaluatedModules?.getModuleSourceMapById(file);
  const { scriptSource } = await state.session.post("Debugger.getScriptSource", {
    scriptId: script.scriptId,
  });
  const found = {
    file,
    wrapper: -script.startColumn,
    starts: lines(scriptSource),
    map: decoded?.map ? new SourceMap(decoded.map) : undefined,
  };
  state.sources.set(script.scriptId, found);
  return found;
}

function start(found, offset) {
  if (offset < found.wrapper) return { file: found.file, line: null };
  if (found.map === undefined) return undefined;
  const at = position(found.starts, offset);
  const column = at.line === 0 ? at.column - found.wrapper : at.column;
  const entry = found.map.findEntry(at.line, column);
  if (entry.generatedLine !== at.line) return undefined;
  return { file: found.file, line: entry.originalLine + 1 };
}

function file(script) {
  if (script === undefined || !script.url.startsWith("file://")) return undefined;
  const path = fileURLToPath(script.url);
  return path === SELF || path.includes("/node_modules/") ? undefined : path;
}

async function started(state) {
  const { result } = await state.session.post("Profiler.takePreciseCoverage");
  const found = [];
  for (const covered of result) {
    const script = state.scripts.get(covered.scriptId);
    const path = file(script);
    if (path === undefined) continue;
    const known = await source(state, script, path);
    for (const each of covered.functions) {
      const [range] = each.ranges;
      if (range.count === 0) continue;
      const begun = start(known, range.startOffset);
      if (begun !== undefined) found.push(begun);
    }
  }
  return found;
}

function write(task, test, starts) {
  const line = { file: task.file.filepath, test, starts };
  appendFileSync(OUT, `${JSON.stringify(line)}\n`);
}

if (OUT !== undefined) {
  globalThis[STATE] ??= await connect();
  const state = globalThis[STATE];
  await started(state);
  let imported = false;
  beforeEach(async ({ task }) => {
    if (imported) return;
    imported = true;
    write(task, null, await started(state));
  });
  afterEach(async ({ task }) => {
    write(task, task.fullTestName, await started(state));
  });
}
