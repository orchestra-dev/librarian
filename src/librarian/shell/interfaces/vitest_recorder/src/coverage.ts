interface Position {
  readonly line: number;
  readonly column: number;
}

interface Entry {
  readonly generatedLine?: number;
  readonly originalLine?: number;
}

interface Script {
  readonly file: string;
  readonly wrapper: number;
  readonly starts: ReadonlyArray<number>;
  readonly entry?: (line: number, column: number) => Entry;
}

type Start =
  | { readonly kind: "module"; readonly file: string }
  | { readonly kind: "function"; readonly file: string; readonly line: number };

type Run =
  | { readonly kind: "import"; readonly file: string }
  | { readonly kind: "test"; readonly file: string; readonly test: string };

const FIRST_LINE = 0;
const NEWLINE = "\n";
const NEWLINE_LENGTH = NEWLINE.length;
const FIRST_LINE_NUMBER = 1;

const lineStarts = (text: string): ReadonlyArray<number> => [
  FIRST_LINE,
  ...Array.from(
    text.matchAll(/\n/gu),
    (match: { readonly index: number }) => match.index + NEWLINE_LENGTH,
  ),
];

const position = (starts: ReadonlyArray<number>, offset: number): Position => {
  const line = starts.findLastIndex((start) => start <= offset);
  return { column: offset - (starts[line] ?? FIRST_LINE), line };
};

const startOf = (script: Readonly<Script>, offset: number): Start | undefined => {
  if (offset < script.wrapper) {
    return { file: script.file, kind: "module" };
  }
  const at = position(script.starts, offset);
  const column = at.line === FIRST_LINE ? at.column - script.wrapper : at.column;
  const found = script.entry?.(at.line, column);
  if (found?.generatedLine !== at.line || found.originalLine === undefined) {
    return undefined;
  }
  return { file: script.file, kind: "function", line: found.originalLine + FIRST_LINE_NUMBER };
};

const recorded = (path: string, self: string): boolean =>
  path !== self && !path.includes("/node_modules/");

const runLine = (run: Readonly<Run>, starts: ReadonlyArray<Start>): string =>
  `${JSON.stringify({ ...run, starts })}${NEWLINE}`;

export { lineStarts, recorded, runLine, startOf };
export type { Script, Start };
