import { appendFileSync } from "node:fs";
import { Session } from "node:inspector";
import type { Debugger, Profiler } from "node:inspector";
import { SourceMap } from "node:module";
import type { SourceMapPayload } from "node:module";
import { env } from "node:process";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach } from "vitest";
import { lineStarts, recorded, runLine, startOf } from "./src/coverage.ts";
import type { Script, Start } from "./src/coverage.ts";

interface Worker {
  readonly evaluatedModules?: {
    readonly getModuleSourceMapById: (id: string) => { readonly map?: SourceMapPayload } | null;
  };
}

interface Recorder {
  readonly session: Session;
  readonly parsed: Map<string, Debugger.ScriptParsedEventDataType>;
  readonly scripts: Map<string, Script>;
}

const SELF = fileURLToPath(import.meta.url);
const STATE = Symbol.for("librarian.vitest");

type Reply<Result> = (error: Error | null, result: Result) => void;

const answered = <Result>(ask: (reply: Reply<Result>) => void): Result => {
  const box: { result?: Result } = {};
  ask((error, result) => {
    if (error !== null) {
      throw error;
    }
    box.result = result;
  });
  if (box.result === undefined) {
    throw new Error("the inspector answered later than it was asked");
  }
  return box.result;
};

const posted = (session: Session, method: string): void => {
  answered<object | undefined>((reply) => {
    session.post(method, reply);
  });
};

const connected = (): Recorder => {
  const session = new Session();
  session.connect();
  const parsed = new Map<string, Debugger.ScriptParsedEventDataType>();
  session.on("Debugger.scriptParsed", ({ params }) => {
    parsed.set(params.scriptId, params);
  });
  posted(session, "Debugger.enable");
  posted(session, "Profiler.enable");
  answered<object | undefined>((reply) => {
    session.post("Profiler.startPreciseCoverage", { callCount: true, detailed: false }, reply);
  });
  return { parsed, scripts: new Map(), session };
};

const sourceMap = (file: string): SourceMap | undefined => {
  const worker = (globalThis as { readonly __vitest_worker__?: Worker }).__vitest_worker__;
  const payload = worker?.evaluatedModules?.getModuleSourceMapById(file)?.map;
  return payload === undefined ? undefined : new SourceMap(payload);
};

const scriptOf = (
  recorder: Recorder,
  parsed: Debugger.ScriptParsedEventDataType,
  file: string,
): Script => {
  const known = recorder.scripts.get(parsed.scriptId);
  if (known !== undefined) {
    return known;
  }
  const { scriptSource } = answered<Debugger.GetScriptSourceReturnType>((reply) => {
    recorder.session.post("Debugger.getScriptSource", { scriptId: parsed.scriptId }, reply);
  });
  const map = sourceMap(file);
  const script: Script = {
    file,
    starts: lineStarts(scriptSource),
    wrapper: -parsed.startColumn,
    ...(map === undefined
      ? {}
      : { entry: (line: number, column: number) => map.findEntry(line, column) }),
  };
  recorder.scripts.set(parsed.scriptId, script);
  return script;
};

const fileOf = (parsed: Debugger.ScriptParsedEventDataType | undefined): string | undefined => {
  if (parsed === undefined || !parsed.url.startsWith("file://")) {
    return undefined;
  }
  const path = fileURLToPath(parsed.url);
  return recorded(path, SELF) ? path : undefined;
};

const started = (recorder: Recorder): ReadonlyArray<Start> => {
  const { result } = answered<Profiler.TakePreciseCoverageReturnType>((reply) => {
    recorder.session.post("Profiler.takePreciseCoverage", reply);
  });
  return result.flatMap((covered) => {
    const parsed = recorder.parsed.get(covered.scriptId);
    const file = fileOf(parsed);
    if (parsed === undefined || file === undefined) {
      return [];
    }
    const script = scriptOf(recorder, parsed, file);
    return covered.functions.flatMap(({ ranges: [range] }) => {
      const start =
        range === undefined || range.count === 0 ? undefined : startOf(script, range.startOffset);
      return start === undefined ? [] : [start];
    });
  });
};

const record = (output: string): void => {
  const shared = globalThis as { [STATE]?: Recorder };
  const recorder = shared[STATE] ?? connected();
  shared[STATE] = recorder;
  started(recorder);
  const imported = { recorded: false };
  beforeEach(({ task }) => {
    if (!imported.recorded) {
      imported.recorded = true;
      appendFileSync(
        output,
        runLine({ file: task.file.filepath, kind: "import" }, started(recorder)),
      );
    }
  });
  afterEach(({ task }) => {
    const run = { file: task.file.filepath, kind: "test", test: task.fullTestName } as const;
    appendFileSync(output, runLine(run, started(recorder)));
  });
};

const output = env["LIBRARIAN_VITEST_RUNS"];
if (output !== undefined) {
  record(output);
}
